"""Project-wise sentiment report: one standalone HTML file the PM opens in a browser.

Built only from saved records (calls, ratings, outcomes, projects): it reads no source
and rates nothing, so running it twice gives the same page. Client calls are grouped
by project with their sentiment; internal calls have their own group with outcomes;
calls with no project sit in Other. The file is self-contained (no scripts from the
web, no network) and stays on the PM's machine: it holds client quotes.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from csa import pipeline
from csa.config import Settings
from csa.models import OutcomeKind, RatingLevel
from csa.setup.tags import ProfileStore, effective_auto_analyse
from csa.store import OutcomeStore, RatingStore

LEVELS = [level.value for level in RatingLevel]
LABEL = {level.value: level.label for level in RatingLevel}
STATUS_TEXT = {
    "not_analysed": "Not analysed (auto-analyse is off)",
    "waiting": "Waiting for analysis",
    "processing": "Wispr is still processing",
    "no_transcript": "No transcript",
}
ALL_TIME_DAYS = 3650     # trend compares with the previous rated call, however old


@dataclass
class CallView:
    meeting_id: str
    title: str
    when: str                    # local time, for display
    start: datetime
    project_code: str | None
    kind: str                    # client | internal | unknown
    status: str                  # rated | outcome | not_analysed | waiting | processing | no_transcript
    rating: dict[str, Any] | None = None
    outcome: dict[str, Any] | None = None
    link: str | None = None
    guesses: list[str] = field(default_factory=list)


@dataclass
class ProjectView:
    code: str
    name: str
    client: str
    calls: list[CallView]
    level: str | None = None         # latest rated call
    previous: str | None = None      # the rated call before it
    auto_analyse: bool = True

    @property
    def trend(self) -> str | None:
        if not self.level or not self.previous:
            return None
        diff = LEVELS.index(self.level) - LEVELS.index(self.previous)
        return "worse" if diff > 0 else "better" if diff < 0 else "same"


@dataclass
class ReportData:
    generated: str
    days: int
    projects: list[ProjectView]
    internal: list[CallView]
    other: list[CallView]

    def summary(self) -> str:
        """One chat line, e.g. "SAMP Watch (worse) · Internal 2 · Other 1"."""
        parts = []
        for p in self.projects:
            if p.level:
                trend = f" ({p.trend})" if p.trend and p.trend != "same" else ""
                parts.append(f"{p.code} {LABEL[p.level]}{trend}")
            else:
                parts.append(f"{p.code} not rated yet")
        if self.internal:
            parts.append(f"Internal {len(self.internal)}")
        if self.other:
            parts.append(f"Other {len(self.other)}")
        return " · ".join(parts) or "No calls in this period."


# ---------- data ----------

def _status(rc: pipeline.ReportCall, rating: Any, outcome: Any, auto_on: bool) -> str:
    if rating:
        return "rated"
    if outcome:
        return "outcome"
    if not rc.entry.has_transcript:
        return "processing" if rc.entry.capture_pending else "no_transcript"
    return "waiting" if auto_on else "not_analysed"


def build_report(settings: Settings, root: Path, days: int,
                 now: datetime | None = None) -> ReportData:
    now = now or datetime.now(timezone.utc)
    tz = ZoneInfo(settings.display_tz)
    calls, projects = pipeline.report_calls(settings, root, ALL_TIME_DAYS, now)
    ratings = {(d["meeting_source"], d["meeting_id"]): d for d in RatingStore(root).load_all()}
    outcomes = {(d["meeting_source"], d["meeting_id"]): d for d in OutcomeStore(root).load_all()}
    profile = ProfileStore(root).load()
    since = now.timestamp() - days * 86400

    by_code: dict[str, ProjectView] = {
        code: ProjectView(code, p.name, p.client, [],
                          auto_analyse=effective_auto_analyse(p, profile))
        for code, p in projects.items()}
    rated_levels: dict[str, list[tuple[datetime, str]]] = {}
    internal: list[CallView] = []
    other: list[CallView] = []

    for rc in calls:
        e, key = rc.entry, (rc.entry.source, rc.entry.meeting_id)
        rating, outcome = ratings.get(key), outcomes.get(key)
        project = by_code.get(e.project_code or "")
        if rating and project:
            rated_levels.setdefault(project.code, []).append((e.start_time, rating["level"]))
        if e.start_time.timestamp() < since:
            continue
        kind = "client" if rating else "internal" if outcome else rc.kind
        view = CallView(
            meeting_id=e.meeting_id, title=e.title, when=f"{e.start_time.astimezone(tz):%a %d %b, %H:%M}",
            start=e.start_time, project_code=e.project_code, kind=kind,
            status=_status(rc, rating, outcome, project.auto_analyse if project else True),
            rating=rating, outcome=outcome, link=rc.meeting.share_link,
            guesses=list(e.group_guesses))
        if project is None:
            other.append(view)
        elif kind == "internal":
            internal.append(view)
        else:
            project.calls.append(view)

    for code, levels in rated_levels.items():
        levels.sort()
        by_code[code].level = levels[-1][1]
        by_code[code].previous = levels[-2][1] if len(levels) > 1 else None

    shown = [p for p in by_code.values() if p.calls or p.level]
    shown.sort(key=lambda p: (-(LEVELS.index(p.level) if p.level else -1), p.code))
    return ReportData(f"{now.astimezone(tz):%d %b %Y, %H:%M}", days, shown, internal, other)


# ---------- HTML ----------

def _e(text: Any) -> str:
    return html.escape(str(text if text is not None else ""), quote=True)


def _badge(level: str | None) -> str:
    if not level:
        return '<span class="badge none">Not rated</span>'
    return f'<span class="badge {_e(level)}">{_e(LABEL[level])}</span>'


def _trend(p: ProjectView) -> str:
    if not p.trend:
        return ""
    text = {"worse": "↑ worse", "better": "↓ better", "same": "→ same"}[p.trend]
    return (f'<span class="trend {p.trend}">{text} than last call '
            f'({_e(LABEL[p.previous])})</span>')


def _link(call: CallView) -> str:
    if not call.link or not call.link.startswith("https://"):
        return ""
    return f' · <a href="{_e(call.link)}" target="_blank" rel="noopener">Open in Wispr</a>'


def _rating_body(r: dict[str, Any]) -> str:
    out = [f'<p class="meta">Confidence: {_e(r.get("confidence"))} · {_e(r.get("coverage"))}</p>']
    reasons = r.get("reasons") or []
    if reasons:
        out.append("<h4>Why</h4><ul class='reasons'>")
        for x in reasons:
            at = f", {_e(x.get('timestamp'))}" if x.get("timestamp") else ""
            out.append(
                f"<li><span class='sign {_e(x.get('weight'))}'>{_e(str(x.get('sign')).replace('_', ' '))}</span> "
                f"{_e(x.get('note'))}<blockquote>“{_e(x.get('quote'))}”"
                f"<cite>{_e(x.get('speaker'))}, {_e(x.get('date'))}{at}</cite></blockquote></li>")
        out.append("</ul>")
    else:
        out.append("<p>No warning signs in the client's words.</p>")
    if r.get("actions"):
        out.append("<h4>Actions</h4><ol>" + "".join(f"<li>{_e(a)}</li>" for a in r["actions"]) + "</ol>")
    return "".join(out)


def _outcome_body(o: dict[str, Any]) -> str:
    out = [f"<p>{_e(o.get('summary'))}</p>"]
    items = o.get("items") or []
    for kind in OutcomeKind:
        mine = [i for i in items if i.get("kind") == kind.value]
        if not mine:
            continue
        note = " <span class='meta'>(reported by our team, not the client's words)</span>" \
            if kind is OutcomeKind.CLIENT_RISK else ""
        out.append(f"<h4>{_e(kind.label)}s{note}</h4><ul class='reasons'>")
        for i in mine:
            extra = ", ".join(x for x in (i.get("owner"), f"due {i['due']}" if i.get("due") else None) if x)
            out.append(f"<li>{_e(i.get('text'))}" + (f" <span class='meta'>[{_e(extra)}]</span>" if extra else "")
                       + f"<blockquote>“{_e(i.get('quote'))}”<cite>{_e(i.get('speaker'))}</cite></blockquote></li>")
        out.append("</ul>")
    if not items:
        out.append("<p>No decisions, blockers or actions found.</p>")
    return "".join(out)


def _call(call: CallView, show_project: bool = False) -> str:
    if call.status == "rated":
        right, body = _badge(call.rating["level"]), _rating_body(call.rating)
    elif call.status == "outcome":
        n = len(call.outcome.get("items") or [])
        right, body = f'<span class="badge internal">{n} outcome(s)</span>', _outcome_body(call.outcome)
    else:
        right = f'<span class="badge none">{_e(STATUS_TEXT[call.status])}</span>'
        body = {"not_analysed": "<p>Say “analyse my calls” to rate it now.</p>",
                "waiting": "<p>It will be analysed the next time you run the report.</p>",
                "processing": "<p>Wispr has not finished it yet; it will be picked up later.</p>",
                "no_transcript": "<p>Wispr has no transcript for this call (probably not recorded).</p>",
                }[call.status]
    if call.project_code is None:
        guess = ", ".join(call.guesses) or "none"
        body = f"<p>No project yet (best guess: {_e(guess)}). Say “sort my calls” to place it.</p>" + body
    tag = f'<span class="tag">{_e(call.project_code)}</span> ' if show_project and call.project_code else ""
    return (f'<details class="call"><summary><span class="when">{_e(call.when)}</span>'
            f'<span class="title">{tag}{_e(call.title)}</span>{right}</summary>'
            f'<div class="body">{body}<p class="meta">Call id {_e(call.meeting_id)}{_link(call)}</p></div></details>')


def render_html(data: ReportData) -> str:
    cards, sections = [], []
    for p in data.projects:
        rated = sum(1 for c in p.calls if c.status == "rated")
        auto = "" if p.auto_analyse else " · auto-analyse off"
        cards.append(
            f'<a class="card lvl-{_e(p.level or "none")}" href="#p-{_e(p.code)}">'
            f'<div class="code">{_e(p.code)}</div><div class="name">{_e(p.name)}</div>'
            f'{_badge(p.level)}{_trend(p)}'
            f'<div class="meta">{len(p.calls)} call(s), {rated} rated{auto}</div></a>')
        calls = "".join(_call(c) for c in p.calls) or "<p class='meta'>No client calls in this period.</p>"
        sections.append(f'<section id="p-{_e(p.code)}"><h2>{_e(p.code)} · {_e(p.name)} '
                        f'<span class="meta">{_e(p.client)}</span></h2>{calls}</section>')
    if data.internal:
        cards.append(f'<a class="card internal" href="#internal"><div class="code">Internal</div>'
                     f'<div class="name">Team calls, outcomes not sentiment</div>'
                     f'<div class="meta">{len(data.internal)} call(s)</div></a>')
        sections.append('<section id="internal"><h2>Internal calls</h2>'
                        + "".join(_call(c, show_project=True) for c in data.internal) + "</section>")
    if data.other:
        cards.append(f'<a class="card other" href="#other"><div class="code">Other</div>'
                     f'<div class="name">Calls with no project yet</div>'
                     f'<div class="meta">{len(data.other)} call(s)</div></a>')
        sections.append('<section id="other"><h2>Other: needs a project</h2>'
                        + "".join(_call(c) for c in data.other) + "</section>")
    if not cards:
        sections.append("<p>No calls in this period.</p>")

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Client Pulse · {_e(data.generated)}</title>
<style>{CSS}</style></head>
<body><header><h1>Client Pulse</h1>
<p class="meta">Last {data.days} days · made {_e(data.generated)} · {_e(data.summary())}</p></header>
<nav class="cards">{''.join(cards)}</nav>
<main>{''.join(sections)}</main>
<footer class="meta">Ratings are set by fixed rules from the client's own words; every reason
quotes them. This file stays on your computer: it contains client quotes.</footer>
</body></html>
"""


def write_report(data: ReportData, reports_dir: Path, today: str) -> Path:
    """Write client-pulse-<date>.html and latest.html; return the dated file."""
    reports_dir.mkdir(parents=True, exist_ok=True)
    page = render_html(data)
    path = reports_dir / f"client-pulse-{today}.html"
    for target in (path, reports_dir / "latest.html"):
        tmp = target.with_suffix(".tmp")
        tmp.write_text(page, encoding="utf-8")
        tmp.replace(target)
    return path


CSS = """
:root{--bg:#f7f7f5;--fg:#1d1d1b;--muted:#6b6b66;--card:#fff;--line:#e3e2dd;
--ok:#2f7d4f;--watch:#b07d10;--concerned:#c2571a;--high:#b3261e;--int:#4a5bb5}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--fg:#ececea;--muted:#a3a39e;
--card:#20201e;--line:#34342f;--ok:#5fbf86;--watch:#e0b04a;--concerned:#f08a4b;--high:#f0645a;--int:#8f9cf0}}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;
background:var(--bg);color:var(--fg)}header,main,nav,footer{max-width:980px;margin:0 auto;padding:0 20px}
h1{font-size:26px;margin:28px 0 4px}h2{font-size:18px;margin:32px 0 10px}h4{margin:14px 0 6px;font-size:14px}
.meta{color:var(--muted);font-size:13px}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:12px;margin-top:20px}
.card{display:block;background:var(--card);border:1px solid var(--line);border-left:5px solid var(--line);
border-radius:10px;padding:14px;color:inherit;text-decoration:none}
.card:hover,.card:focus-visible{outline:2px solid var(--int);outline-offset:1px}
.card .code{font-weight:700;font-size:17px}.card .name{color:var(--muted);font-size:13px;margin-bottom:8px}
.lvl-no_warning{border-left-color:var(--ok)}.lvl-watch{border-left-color:var(--watch)}
.lvl-concerned{border-left-color:var(--concerned)}.lvl-high_risk{border-left-color:var(--high)}
.card.internal{border-left-color:var(--int)}
.badge{display:inline-block;font-size:12px;font-weight:600;padding:2px 9px;border-radius:99px;
border:1px solid currentColor;white-space:nowrap}
.badge.no_warning{color:var(--ok)}.badge.watch{color:var(--watch)}.badge.concerned{color:var(--concerned)}
.badge.high_risk{color:var(--high)}.badge.internal{color:var(--int)}.badge.none{color:var(--muted)}
.trend{display:block;font-size:12px;margin-top:6px}.trend.worse{color:var(--high)}.trend.better{color:var(--ok)}
.call{background:var(--card);border:1px solid var(--line);border-radius:10px;margin:8px 0}
.call summary{display:flex;gap:12px;align-items:center;padding:11px 14px;cursor:pointer;list-style:none}
.call summary::-webkit-details-marker{display:none}
.call summary .when{color:var(--muted);font-size:13px;min-width:120px}.call summary .title{flex:1}
.call .body{padding:0 14px 12px;border-top:1px solid var(--line)}
.tag{font-size:11px;font-weight:700;color:var(--int);margin-right:4px}
.reasons{padding-left:18px}.reasons li{margin:8px 0}
.sign{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.03em;margin-right:4px}
.sign.strong{color:var(--high)}.sign.supporting{color:var(--watch)}.sign.positive{color:var(--ok)}
blockquote{margin:6px 0 0;padding:6px 10px;border-left:3px solid var(--line);font-style:italic}
cite{display:block;font-style:normal;color:var(--muted);font-size:12px;margin-top:2px}
footer{margin:36px auto 40px}a{color:var(--int)}
"""
